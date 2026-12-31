"""The store plus what is only true right now: waiting helpers, open pages, one-time codes.

Methods named after a window's action take its process number first. The server calls them.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from . import __version__, catch, rules, system, words
from .home import home, remove
from .store import ALL_AGENTS, FROM_HOOKS, PROMPTS, WINDOW_KINDS, Refused, Store

HOLD = 25.0  # how long a helper's call waits for a post
HELPER_GONE = 40.0  # no call for this long: nobody is listening
CODE_LIFE = 60.0
JUST_NOW = 600.0  # a window that has just posted isn't asked how it went

Reply = dict[str, Any]


class Feed:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.closing = False
        self._changed = threading.Condition()
        self._rev = 0
        self._helpers: dict[int, tuple[float, float]] = {}  # window: helper's start, last call
        self._handed: dict[int, tuple[int, float]] = {}  # window: what went with a prompt, when
        self._titled: dict[int, float] = {}  # window: when a title went with a prompt
        self._joined: dict[int, float] = {}  # window: when
        self._ended: set[int] = set()
        self._codes: dict[str, float] = {}
        self._pages = 0
        self._born = self._last_life = time.monotonic()

    # changes

    def _touch(self) -> None:
        with self._changed:
            self._rev += 1
            self._changed.notify_all()

    def close(self) -> None:
        self.closing = True
        with self._changed:
            self._changed.notify_all()  # it ends every wait, but it is no change

    def next_change(self, seen: int, wait: float) -> int:
        with self._changed:
            self._changed.wait_for(lambda: self._rev != seen or self.closing, wait)
            return self._rev

    # what hooks report

    def start(
        self, pid: int, session: str, cwd: str, title: str | None = None, source: str = "startup"
    ) -> Reply:
        self._ended.discard(pid)
        self._joined[pid] = time.monotonic()
        window = self._join(pid, session, cwd, title, source)
        if source == "clear":  # the questions went with the chat
            self.store.clear_asks(pid, WINDOW_KINDS)
        self._touch()
        if window["left"]:
            return {}
        self.store.set_told(pid)
        reply = {"rules": self._rules(window)}
        if source != "compact":  # that comes in the middle of work
            reply["note"] = (
                f"Perch: this window is @{window['name']} {window['emoji']}"
                f"{'' if window['named'] else ' until it picks a name'}."
                f"{'' if self._pages else ' To see the page, type ! perch open'}"
            )
        return reply

    def _join(self, pid: int, session: str, cwd: str, title: str | None, source: str) -> Reply:
        if source in ("resume", "listen"):
            self.sweep()  # the card of a window that crashed can then come back
        return self.store.start(pid, session, cwd, title, source)

    def turn(
        self,
        pid: int,
        session: str,
        title: str | None = None,
        cwd: str = "",
        at: float | None = None,
        typed: bool = False,
    ) -> Reply:
        """A prompt was sent. Rules and posts go back only if nothing else delivers them."""
        window = self.store.window(pid) or self._join(pid, session, cwd, title, "listen")
        if window["left"]:
            return {}
        title = self.store.retitle(pid, title)
        if title:
            self._titled[pid] = self.store.now()
        self.store.set_state(pid, "working", at)
        # typing there is the answer to a question without a box, too
        self.store.clear_asks(pid, WINDOW_KINDS if typed else FROM_HOOKS, at)
        reply: Reply = {"title": title} if title else {}
        if not window["told"]:
            reply["rules"] = self._rules(self.store.window(pid) or window)
            self.store.set_told(pid)
        if self._handed.pop(pid, None) or not self._listening(pid):
            self.store.give_back(pid)  # the prompt before this one never became a turn
        lines = [] if self._listening(pid) else self.store.take(pid)
        if lines:
            self._handed[pid] = self.store.on_its_way(pid), self.store.now()
            reply["lines"] = lines
        self._touch()
        return reply

    def _went_on(self, pid: int, at: float | None, agent: str = "") -> None:
        """The turn goes on, so what went with its prompt has arrived. Esc while the hook runs
        puts the prompt back into the box, and the posts would be lost if they counted before."""
        if agent:
            return
        batch, handed = self._handed.get(pid, (0, 0.0))
        if batch and (at is None or at >= handed):
            self._handed.pop(pid, None)
            self.store.arrived(pid, batch)
        titled = self._titled.get(pid)
        if titled is not None and (at is None or at >= titled):
            self._titled.pop(pid, None)
            self.store.title_arrived(pid)

    def asks(
        self,
        pid: int,
        kind: str,
        text: str,
        at: float | None = None,
        agent: str = "",
        late: bool = False,
    ) -> Reply:
        if not late:  # that one can be about a subagent, and doesn't say so
            self._went_on(pid, at, agent)
        self.store.ask(pid, kind, text, at, agent, late)
        self._touch()
        return {}

    def moved(
        self, pid: int, at: float | None = None, agent: str = "", freed: bool = False
    ) -> Reply:
        """The window went on, or one of its subagents did, so nobody waits there any more. `freed`:
        it did something else after auto mode had blocked a call."""
        self._went_on(pid, at, agent)
        rested = None if agent else self.store.went_on(pid, at)
        if rested is not None:  # somebody has allowed what was blocked before that
            self.store.clear_asks(pid, ("blocked",), rested)
        self.store.clear_asks(pid, (*FROM_HOOKS, "blocked") if freed else FROM_HOOKS, at, agent)
        self._touch()
        return {}

    def rest(
        self,
        pid: int,
        at: float | None = None,
        running: int = 0,
        alone: bool = False,
        error: str = "",
        interrupted: bool = False,
    ) -> Reply:
        """A turn ended. Its subagents can go on in the background, and wait for an answer there,
        unless it is `alone`. Who interrupts the window has seen all of its questions."""
        self._went_on(pid, at, ALL_AGENTS if interrupted else "")
        self.store.set_state(pid, "idle", at, running)
        agent = ALL_AGENTS if interrupted or alone else ""
        kinds = PROMPTS if error else FROM_HOOKS
        self.store.clear_asks(pid, (*kinds, "blocked") if interrupted else kinds, at, agent)
        if error:
            self.store.ask(pid, "stopped", f"Stopped: {error}", at)
        self._touch()
        return {}

    def end(self, pid: int) -> Reply:
        self._ended.add(pid)
        self.store.end(pid)
        self._touch()
        return {}

    # the helper

    def listen(
        self,
        pid: int,
        session: str,
        cwd: str,
        started: float,
        got: int | None = None,
        wait: float = HOLD,
        gone: Callable[[], bool] = lambda: False,
    ) -> Reply:
        """Wait for posts. `got` is the batch the helper has printed; what it doesn't confirm is
        offered again. A window can briefly have two helpers, after /reload-plugins; only the
        newer one gets posts."""
        if got is not None:
            self.store.arrived(pid, got)
        started = min(started, time.time())  # or a wrong clock would silence every later helper
        newest = self._helpers.get(pid, (0.0, 0.0))[0]
        if started < newest:
            return {"quiet": True}
        if pid not in self._handed:
            self.store.give_back(pid)
        news = started > newest or not self._listening(pid)
        self._helpers[pid] = (started, time.monotonic())
        if pid not in self._ended and self.store.window(pid) is None:
            self._join(pid, session, cwd, None, "listen")
            news = True
        if news:
            self._touch()
        end = time.monotonic() + wait
        with self._changed:
            while not self.closing:
                if self._helpers.get(pid, (0.0, 0.0))[0] != started:
                    return {"quiet": True}
                lines = [] if gone() else self.store.take(pid)
                if lines:
                    self._touch()
                    return {"lines": lines, "batch": self.store.on_its_way(pid)}
                left = end - time.monotonic()
                if left <= 0:
                    break
                self._changed.wait(left)
            self._helpers[pid] = (started, time.monotonic())
        return {}

    def give_back(self, pid: int) -> None:
        self.store.give_back(pid)

    def _helped(self, pid: int) -> bool:
        """Whether its helper brings it posts, or may still be starting."""
        new = time.monotonic() - self._joined.get(pid, self._born) < HELPER_GONE
        return new or self._listening(pid)

    def _listening(self, pid: int) -> bool:
        return time.monotonic() - self._helpers.get(pid, (0.0, -1e9))[1] < HELPER_GONE

    # what windows run

    def post(self, pid: int, text: str, once: str | None = None) -> Reply:
        got = self.store.post(pid, text, once)
        self._touch()
        to = f" to {', '.join('@' + name for name in got['to'])}" if got["to"] else ""
        said = f"Posted (#{got['id']}){to}."
        if got["held"]:
            said += (
                f" Delivery to {', '.join('@' + name for name in got['held'])} is on hold: "
                f"that's a lot of posts in a short time. {self._owner} can let you go on."
            )
        return {"text": said}

    def card(self, pid: int, **fields: Any) -> Reply:
        began, ended = self.store.set_card(pid, **fields)
        self._touch()
        window, said = self.store.window(pid), "Card updated."
        if window and began and not window["named"]:
            said += (
                f" It still says @{window['name']} {window['emoji']}, a bird's name from the start."
                " What would this window like to be called? `perch name WORD EMOJI`"
            )
        elif window and ended and not (window["private"] or self.store.has_posted(pid, JUST_NOW)):
            said += (
                " That's the last step. Once it's done: how did it go? `perch post 'text'` tells"
                " the others."
            )
        return {"text": said}

    def ask(self, pid: int, text: str = "", done: bool = False) -> Reply:
        if done:
            self.store.clear_asks(pid, ["ask"])
        else:
            self.store.ask(pid, "ask", text)
        self._touch()
        return {
            "text": "Cleared." if done else f"{self._owner} can see that this window is waiting."
        }

    def react(self, pid: int, post: int, emoji: str) -> Reply:
        self.store.react(pid, post, emoji)
        self._touch()
        return {"text": "Done."}

    def name(self, pid: int, name: str, emoji: str | None = None) -> Reply:
        window = self.store.rename(pid, name, emoji)
        self._touch()
        return {"text": f"This window is now @{window['name']} {window['emoji']}."}

    def private(self, pid: int, on: bool) -> Reply:
        window = self.store.window(pid)
        if window is None:
            raise Refused("This window isn't on the feed. `perch join` puts it there.")
        if not on:  # otherwise a window could undo the owner's choice
            raise Refused(f"Only {self.store.owner or 'the owner'} can turn that off, on the page.")
        self.store.set_private(window["id"], True)
        self._touch()
        return {"text": "Only this window's name and state show now."}

    def leave(self, pid: int) -> Reply:
        self.store.set_left(pid, True)
        catch.set_alone(pid, False)  # nobody would see it, or could switch it off
        self._touch()
        said = "This window is off the feed. Posts still waiting for it are dropped."
        return {"text": f"{said} `perch join` brings it back."}

    def join(self, pid: int, session: str, cwd: str) -> Reply:
        if self.store.window(pid) is None:
            self.store.start(pid, session, cwd, None, "listen")
        self.store.set_left(pid, False)
        self.store.set_told(pid)
        self._touch()
        window = self.store.window(pid)
        return {"text": self._rules(window) if window else ""}

    def read(self, pid: int | None = None, query: str = "", limit: int = 20) -> Reply:
        me = self.store.window(pid) if pid is not None else None
        if pid is not None and me is None:
            raise Refused("This window isn't on the feed. `perch join` puts it there.")
        if me and not me["hooks"]:  # the safety catch is one of them
            raise Refused(
                "Perch's hooks don't answer in this window, so it can't show other people's "
                "posts here."
            )
        shown = self.store.snapshot()
        out = ["Here now:"]
        for w in shown["windows"]:
            job = f": {w['job']}" if w.get("job") else ""
            step = f" (step {w['step']} of {w['total']})" if w.get("step") and w["total"] else ""
            mine = ", this window" if me and me["id"] == w["id"] else ""
            waiting = f"waiting on {self.store.owner or 'the owner'}"
            state = {"waiting": waiting}.get(w["state"], w["state"])
            out.append(f"@{w['name']} {w['emoji']} {state}{mine}{job}{step}")
        out += ["", "Latest posts, newest first:"]
        posts = self.store.posts(query, limit=limit)
        if not posts:
            out.append("None with these words." if query else "None yet.")
        for p in posts:
            who = f"{p['name']}, on the page" if p["owner"] else f"@{p['name']} {p['emoji']}"
            liked = "".join(f" [{r['emoji']} {r['count']}]" for r in p["reactions"])
            when = words.ago(self.store.now() - p["at"])
            out.append(f"#{p['id']} {who}, {when}: {p['text']}{liked}")
        return {"text": "\n".join(out)}

    def status(self, pid: int | None = None) -> Reply:
        """`pid`: the window this is asked in, if any."""
        reply = {"version": __version__, "windows": len(self.store.snapshot()["windows"])}
        me = self.store.window(pid) if pid is not None else None
        if me and not me["left"]:
            reply["window"] = f"@{me['name']} {me['emoji']}"
            reply["alone"] = catch.works_alone(me["pid"])
        return {**reply, "pages": self._pages}

    # the page

    def code(self) -> Reply:
        """A code for the page's address. It works once, for a minute."""
        now, code = time.time(), secrets.token_urlsafe(24)
        with self._changed:
            self._codes = {c: end for c, end in self._codes.items() if end > now}
            self._codes[code] = now + CODE_LIFE
        return {"code": code}

    def enter(self, code: str) -> bool:
        with self._changed:
            return time.time() < self._codes.pop(code, 0.0)

    @contextmanager
    def page(self) -> Iterator[None]:
        with self._changed:
            self._pages += 1
        try:
            yield
        finally:
            with self._changed:
                self._pages -= 1
                self._last_life = time.monotonic()

    def state(self) -> Reply:
        return self.store.snapshot(self._helped, catch.works_alone)

    def page_post(self, text: str, once: str | None = None) -> Reply:
        got = self.store.post(None, text, once)
        self._touch()
        return got

    def page_react(self, post: int, emoji: str) -> Reply:
        self.store.react(None, post, emoji)
        self._touch()
        return {}

    def page_clear(self, id: int) -> Reply:
        self.store.clear_ask(id)
        self._touch()
        return {}

    def page_allow(self, id: int) -> Reply:
        self.store.allow_pair(id)
        self._touch()
        return {}

    def page_private(self, id: int, on: bool) -> Reply:
        self.store.set_private(id, on)
        self._touch()
        return {}

    def page_alone(self, id: int, on: bool) -> Reply:
        """The window hears of it in the rules, with its next prompt."""
        pid = self.store.pid_of(id)
        if pid is None:
            raise Refused("That window is no longer on the page.")
        catch.set_alone(pid, on)
        self.store.set_told(pid, False)
        self._touch()
        return {}

    def page_owner(self, name: str) -> Reply:
        self.store.owner = name
        self._touch()
        return {}

    def page_alerts(self, on: bool) -> Reply:
        self.store.alerts = on
        self._touch()
        return {}

    # looking after itself

    def sweep(self) -> None:
        """Close windows whose process is gone, and forget what they left behind."""
        for pid in self.store.open_pids():
            if not system.alive(pid):
                self.end(pid)
        for file in (home() / "run").glob("*.*"):
            number = file.name.split(".")[0]
            if not (number.isdigit() and system.alive(int(number))) or _left_over(file):
                remove(file)
        known = {*self._helpers, *self._handed, *self._titled, *self._joined, *self._ended}
        for pid in [pid for pid in known if not system.alive(pid)]:
            self._helpers.pop(pid, None)
            self._handed.pop(pid, None)
            self._titled.pop(pid, None)
            self._joined.pop(pid, None)
            self._ended.discard(pid)
        if self._pages or self.store.open_pids():
            self._last_life = time.monotonic()

    def alone_for(self) -> float:
        """Seconds since the last open window or page."""
        return 0.0 if self._pages else time.monotonic() - self._last_life

    @property
    def _owner(self) -> str:
        return self.store.owner or "The owner"

    def _rules(self, window: dict[str, Any]) -> str:
        alone = catch.works_alone(window["pid"])
        return rules.text(self.store.owner, window["name"], window["emoji"], window["named"], alone)


def _left_over(file: Path) -> bool:
    """A half-written file that nobody is going to finish."""
    try:
        return file.suffix == ".new" and time.time() - file.stat().st_mtime > 60
    except FileNotFoundError:
        return False
