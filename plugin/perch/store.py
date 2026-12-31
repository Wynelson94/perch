"""The feed's data and every rule about it: names, cards, posts, delivery, limits, questions.

Windows are identified by the process number of their Claude Code window. The session ID can't do
that: it changes on /clear. Each public method is one transaction.
"""

from __future__ import annotations

import os
import random
import re
import sqlite3
import threading
import time
import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from . import words
from .keycheck import find_secret

STALE_AFTER = 15 * 60
A_MOMENT = 40  # seconds that a hook may take to report after a window started or was woken
A_BREATH = 2  # seconds in which the last reports of a turn come in after its end
PORTION = 7_000  # characters at once; Claude Code puts hook output over 10,000 into a file
WAKES_PER_HOUR = 10
WAKES_FOR = 2 * 3600  # seconds; an older post waits for the window's next turn
A_WHILE = 300  # seconds after which a post says how old it is
PAIR_POSTS, PAIR_SECONDS = 6, 10 * 60
CARD_LIMITS = {"job": 120, "done": 400, "next": 200}
PROMPTS = ("box", "plan", "permission")
FROM_HOOKS = (*PROMPTS, "stopped")  # cards that go when the window goes on
WINDOW_KINDS = (*FROM_HOOKS, "blocked", "ask")
# Claude Code asks about a call that auto mode has blocked, but only when the turn is over.
ASKED = "(kind != 'blocked' OR win NOT IN (SELECT id FROM windows WHERE state = 'working'))"
ALL_AGENTS = "*"  # the window and its subagents
# Of the posts p, those that may be seen: the owner's, and those of windows that aren't private.
OPENLY = "(p.win IS NULL OR p.win NOT IN (SELECT id FROM windows WHERE private))"
SHOWN, GONE, PUT_AWAY = 0, 1, 2  # a card; the last one by hand, while its window still waits
EVERYONE = ("all", "everyone")

BIRDS = """wren finch heron lark swift raven owl crane dove egret falcon gull hawk ibis kestrel
linnet magpie nuthatch oriole osprey petrel plover puffin quail rook sparrow starling stork swallow
tern thrush toucan warbler avocet bittern bunting condor curlew dunnock siskin""".split()
EMOJI = """🐦 🦉 🦆 🦅 🦢 🦜 🐧 🐤 🦩 🦚 🐝 🦋 🐢 🐙 🦊 🐼 🐨 🦁 🐸 🐳 🦀 🐞 🦔 🦦 🦥 🐬 🦒 🐘 🦓 🐿
🦎 🐌 🌵 🍄 🌻 🍀 🌈 ⭐ 🍉 🥝 🍋 🫐 🎈 🧩 🎸 🪁 🚲 ⛵""".split()

OWNER_PICTURE = "🙂"  # on the page
NOT_NAMES = (*EVERYONE, "owner", "the-owner", "you", "perch", "claude", "system")
_LABEL = r"(?:on the perch page(?:, to every window)?|another claude window)(?:, \d+ \w+ ago)?\s*"
_FORGED = re.compile(rf"{_LABEL}[:;>|=~\u2192]|,\s*{_LABEL}[\u2010-\u2015-]")
_FLAG = re.compile("[\U0001f1e6-\U0001f1ff]{2}")
_LETTERS = re.compile("[\u2460-\u24ff\U0001f100-\U0001f1ff]")  # in a circle or a box

PICKED = 2  # in `named`: the window picked its name itself. Before 0.1.4 that was 1, as for /rename
VERSION = 1  # of the tables
_TABLES = f"""
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE windows (
    id INTEGER PRIMARY KEY, pid INTEGER NOT NULL, session TEXT NOT NULL, folder TEXT NOT NULL,
    title TEXT, name TEXT NOT NULL, emoji TEXT NOT NULL, was TEXT,
    named INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL, state_at REAL NOT NULL, heard_at REAL NOT NULL DEFAULT 0,
    sent_at REAL NOT NULL DEFAULT 0, running INTEGER NOT NULL DEFAULT 0,
    told INTEGER NOT NULL DEFAULT 0, hooks INTEGER NOT NULL DEFAULT 0,
    private INTEGER NOT NULL DEFAULT 0, away INTEGER NOT NULL DEFAULT 0, closed_at REAL,
    job TEXT, step INTEGER, total INTEGER, done TEXT, next TEXT, card_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX open_windows ON windows (pid) WHERE closed_at IS NULL;
CREATE TABLE talks (session TEXT NOT NULL, win INTEGER NOT NULL, PRIMARY KEY (session, win));
CREATE TABLE posts (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, win INTEGER, name TEXT, emoji TEXT,
    text TEXT NOT NULL, once TEXT
);
CREATE TABLE deliveries (
    post INTEGER NOT NULL, win INTEGER NOT NULL, wakes TEXT NOT NULL, state TEXT NOT NULL,
    batch INTEGER, PRIMARY KEY (post, win)
);
CREATE INDEX deliveries_by_window ON deliveries (win, state);
CREATE TABLE reactions (
    post INTEGER NOT NULL, win INTEGER NOT NULL, emoji TEXT NOT NULL, PRIMARY KEY (post, win, emoji)
);
CREATE TABLE asks (
    id INTEGER PRIMARY KEY, win INTEGER, other INTEGER, kind TEXT NOT NULL, text TEXT NOT NULL,
    at REAL NOT NULL, agent TEXT NOT NULL DEFAULT '', cleared INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE clears (
    win INTEGER, kind TEXT, agent TEXT, at REAL NOT NULL, PRIMARY KEY (win, kind, agent)
);
CREATE TABLE wakes (batch INTEGER PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE pairs (a INTEGER, b INTEGER, after_post INTEGER NOT NULL, PRIMARY KEY (a, b));
PRAGMA user_version = {VERSION};
"""
# What Perch called a talk in a window, or NULL when its title is from a person. Until a new one has
# arrived, also the one `before`. It needs no new number: older versions don't look at this table.
_TITLES = """CREATE TABLE IF NOT EXISTS titles (
    session TEXT, win INTEGER, title TEXT, before TEXT, PRIMARY KEY (session, win)
)"""

Row = sqlite3.Row


class Refused(Exception):
    """The feed said no. The text is safe to show and never contains what was refused."""


class Newer(Exception):
    """The file was written by a newer Perch."""


class Damaged(Exception):
    """The file is no feed, or a part of it can't be read any more."""


class Store:
    def __init__(self, path: Path | str, now: Callable[[], float] = time.time) -> None:
        self.now = now
        self._lock = threading.RLock()
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = Row
        for attempt in range(100):
            try:
                self._open()
                return
            except sqlite3.OperationalError as e:
                # Another process is opening it too. Some versions of SQLite don't wait here.
                if "locked" not in str(e) or attempt == 99:
                    raise
                time.sleep(0.05)
            except sqlite3.DatabaseError as e:
                self._db.close()
                raise Damaged(str(e)) from None

    def _open(self) -> None:
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = NORMAL")
        self._db.execute("PRAGMA secure_delete = ON")  # or what is erased stays in the file
        found = self._one("PRAGMA quick_check(1)")[0]
        if found != "ok":
            raise sqlite3.DatabaseError(found)
        with self._change():
            version = self._one("PRAGMA user_version")[0]
            if version > VERSION:
                raise Newer("The feed was written by a newer Perch, so this one leaves it alone.")
            if not version:
                for statement in _TABLES.split(";"):
                    self._db.execute(statement)
            self._db.execute(_TITLES)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def notice(self, text: str) -> None:
        """A card about Perch itself, for the person."""
        with self._change():
            self._run("INSERT INTO asks (kind, text, at) VALUES ('notice', ?, ?)", text, self.now())

    # the owner

    @property
    def owner(self) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = 'owner'").fetchone()
            return str(row[0]) if row else None

    @owner.setter
    def owner(self, name: str) -> None:
        _no_secrets(name)
        name = _cut(words.clean(name), 40)
        if not name:
            raise Refused("The name is empty.")
        with self._change():
            if name != self.owner:  # the windows know posts by the old name
                self._run("UPDATE windows SET told = 0")
            self._run("INSERT OR REPLACE INTO meta VALUES ('owner', ?)", name)
            for row in self._open_rows():
                if row["name"] == words.slug(name):
                    self._call(row, self._free_name(row["name"], row["id"]))

    @property
    def _owner(self) -> str:
        return self.owner or "The owner"

    @property
    def alerts(self) -> bool:
        """Whether the owner wants alerts. A browser only knows whether it may show them, and that
        for one address, which is a new one each time Perch starts."""
        with self._lock:
            return bool(self._one("SELECT 1 FROM meta WHERE key = 'alerts'"))

    @alerts.setter
    def alerts(self, on: bool) -> None:
        with self._change():
            self._run("DELETE FROM meta WHERE key = 'alerts'")
            if on:
                self._run("INSERT INTO meta VALUES ('alerts', 'on')")

    # windows

    def start(
        self, pid: int, session: str, cwd: str, title: str | None = None, source: str = "startup"
    ) -> dict[str, Any]:
        """Join, keep the card this window already has, or get back the one its talk had."""
        title = _title(title)
        cwd = cwd.rstrip("\\/")
        folder = words.clean(re.split(r"[\\/]", cwd)[-1])
        folder = "" if find_secret(folder) else _cut(folder, 60)
        if cwd == os.path.expanduser("~"):  # its name is the account's, often a person's
            folder = "home folder"
        with self._change():
            row, private = self._row(pid), False
            ours = self._ours(title, session)
            if source == "clear" and row is not None:  # it takes the title of the last talk along
                ours = ours or self._ours(title, row["session"])
            if source == "fork":  # so does this one, and nothing says which talk it comes from
                theirs = self._one("SELECT 1 FROM windows WHERE title = ?", title)
                ours = ours or (self._ours(title) and not theirs)
            if row is not None and row["session"] != session and source in ("startup", "resume"):
                private = source == "resume" and bool(row["private"])  # the window stays private
                self._close(row)
                row = None
            private = private or bool(
                self._one(
                    "SELECT 1 FROM windows WHERE private"
                    " AND id IN (SELECT win FROM talks WHERE session = ?)",
                    session,
                )
            )
            if source == "fork" and (row is None or row["session"] == session):
                # not /branch in this window: nothing says which one it was, so the folder has to do
                private = private or bool(
                    self._one("SELECT 1 FROM windows WHERE private AND folder = ?", folder)
                )
            if row is None and source in ("resume", "listen"):  # the helper can be faster
                row = self._reopen(pid, session)
            if row is None:
                given = words.slug(title or "")
                name = self._free_name(given or self._bird())
                win = self._run(
                    "INSERT INTO windows"
                    " (pid, session, folder, title, name, emoji, named, state, state_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, 'idle', ?)",
                    *(pid, session, folder, None if ours else title, name, self._free_emoji()),
                    *(PICKED if ours else bool(given), self.now()),
                ).lastrowid
            else:
                win = row["id"]
                self._run(
                    "UPDATE windows SET session = ?, folder = ? WHERE id = ?", session, folder, win
                )
                if not ours:
                    self._retitle(row, title)
                elif not row["named"]:  # the helper was faster, and it doesn't know the title
                    self._call(row, self._free_name(words.slug(title or ""), win))
                    self._set(row, named=PICKED)
            self._run("INSERT OR REPLACE INTO talks VALUES (?, ?)", session, win)
            if title:
                self._note_title(session, win, title if ours else None)
            if private:
                self._run("UPDATE windows SET private = 1 WHERE id = ?", win)
            if source != "listen":  # a hook reported it
                self._run("UPDATE windows SET hooks = 1 WHERE id = ?", win)
            return self._public(self._one("SELECT * FROM windows WHERE id = ?", win))

    def window(self, pid: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._row(pid)
            return self._public(row) if row else None

    def open_pids(self) -> list[int]:
        with self._lock:
            return [row["pid"] for row in self._open_rows()]

    def pid_of(self, window_id: int) -> int | None:
        """Of a window that is on the page."""
        with self._lock:
            row = self._one(
                "SELECT pid FROM windows WHERE id = ? AND closed_at IS NULL AND NOT away", window_id
            )
            return int(row["pid"]) if row else None

    def set_told(self, pid: int, told: bool = True) -> None:
        """Whether it has heard the rules as they are now."""
        self._update(pid, told=int(told))

    def set_state(self, pid: int, state: str, at: float | None = None, running: int = 0) -> None:
        """What a hook reports. Reports can arrive out of order, so an older one says nothing but
        that the hooks work. `running` counts what goes on in the background of a resting window."""
        if state not in ("working", "idle"):
            raise ValueError("unknown state")
        at = self._when(at)
        with self._change():
            row = self._row(pid)
            if row is None:
                return
            self._set(row, hooks=1, sent_at=0)
            if at >= row["heard_at"]:
                self._set(row, heard_at=at, running=running)
                if state != row["state"]:
                    self._set(row, state=state, state_at=at)

    def went_on(self, pid: int, at: float | None = None) -> float | None:
        """Claude finished a step there, so it is working, even if its turn was reported as over:
        another plugin's hook can send it back to work when it wants to stop. And the end of one
        turn can be reported after the prompt that starts the next. If the window was at rest,
        this says since when."""
        at = self._when(at)
        with self._change():
            row = self._row(pid)
            if row is None or at - row["state_at"] <= A_BREATH:
                return None
            self.set_state(pid, "working", at)
            return row["state_at"] if row["state"] == "idle" else None

    def _when(self, at: float | None) -> float:
        """A time from a caller, never later than now."""
        return self.now() if at is None else min(at, self.now())

    def retitle(self, pid: int, title: str | None) -> str | None:
        """What Claude Code calls this talk. A title from a person stays, and when it is new, the
        window goes by it, too. For the others, returns the title that the talk should get now:
        the name that its window has picked."""
        given, title = bool(title), _title(title)
        with self._change():
            row = self._row(pid)
            if row is None:
                return None
            talk = row["session"], row["id"]
            sql = "SELECT title, before FROM titles WHERE session = ? AND win = ?"
            known = self._one(sql, *talk)
            sql = "SELECT 1 FROM titles WHERE session = ? AND title IS NULL"
            person = self._one(sql, row["session"]) is not None  # gave it one, in any window
            # A talk can be open in two windows, and then they share its title. One that looks
            # like a key is a person's, too.
            if given and not self._ours(title, row["session"]) or person and not given:
                self._retitle(row, title)
                self._note_title(*talk, None)
                return None
            if known and known["before"] and title == known["title"]:
                self._note_title(*talk, title)  # it has arrived, even if the server has restarted
            if person:
                return None
            picked = row["named"] == PICKED or (row["named"] and row["title"] is None)
            if not picked or title == row["name"]:
                return None
            self._note_title(*talk, row["name"], before=title)
            return str(row["name"])

    def title_arrived(self, pid: int) -> None:
        """Until then the talk can still have the one before. After that, only a person can give
        it that one again."""
        with self._change():
            row = self._row(pid)
            if row:
                talk = row["session"], row["id"]
                self._run("UPDATE titles SET before = NULL WHERE session = ? AND win = ?", *talk)

    def _ours(self, title: str | None, session: str | None = None) -> bool:
        """Whether Perch gave this title to a talk, that one or any. Claude Code reports it just
        like one from a person, also when an older talk comes back."""
        sql = "SELECT 1 FROM titles WHERE ? IN (title, before) AND session = coalesce(?, session)"
        return bool(self._one(sql, title, session))

    def _note_title(
        self, session: str, win: int | None, title: str | None, before: str | None = None
    ) -> None:
        """What Perch calls this talk in this window. None: its title is from a person."""
        self._run("INSERT OR REPLACE INTO titles VALUES (?, ?, ?, ?)", session, win, title, before)

    def rename(self, pid: int, name: str, emoji: str | None = None) -> dict[str, Any]:
        _no_secrets(name)
        wanted = words.slug(name)
        if not wanted or wanted in self._reserved():
            raise Refused("That name can't be used. Try another short word.")
        if emoji is not None:
            emoji = _emoji(emoji)
            if emoji.startswith(OWNER_PICTURE):
                raise Refused(f"{OWNER_PICTURE} is the owner's picture. Pick another one.")
        with self._change():
            row = self._here(pid)
            for other in self._open_rows():
                if other["id"] != row["id"]:
                    if other["name"] == wanted:
                        raise Refused(f"@{wanted} is taken.")
                    if emoji and other["emoji"] == emoji:
                        raise Refused(f"{emoji} is taken by @{other['name']}.")
            self._call(row, wanted, emoji)
            self._set(row, named=PICKED)
            return self._public(self._row(pid) or row)

    def close_older(self, started: float) -> None:
        """Close the windows last heard from before the computer started. Their process numbers
        can belong to other programs by now."""
        with self._change():
            for row in self._open_rows():
                if max(row["state_at"], row["heard_at"], row["card_at"]) < started:
                    self._close(row)

    def end(self, pid: int) -> None:
        with self._change():
            row = self._row(pid)
            if row:
                self._close(row)

    def set_left(self, pid: int, left: bool) -> None:
        with self._change():
            row = self._row(pid)
            if row:
                if left:  # a paused pair stays paused: leaving must not be a way out of it
                    self._clear("win = ? AND kind != 'runaway'", row["id"])
                    self._miss(row, "dropped")
                self._set(row, away=int(left))

    def set_private(self, window_id: int, on: bool) -> None:
        """On every card of its talks, or an older one would bring it back."""
        with self._change():
            self._run(
                "UPDATE windows SET private = ? WHERE id IN (SELECT win FROM talks"
                " WHERE session IN (SELECT session FROM talks WHERE win = ?))",
                *(int(on), window_id),
            )

    def set_card(
        self,
        pid: int,
        *,
        job: str | None = None,
        step: int | None = None,
        total: int | None = None,
        done: str | None = None,
        next: str | None = None,
    ) -> tuple[bool, bool]:
        """Whether this began another job, and whether it reached the last step."""
        texts = {"job": job, "done": done, "next": next}
        new: dict[str, Any] = {}
        for field, text in texts.items():
            if text is not None:
                text = words.clean(text)
                _no_secrets(text)
                _no_labels(text)
                new[field] = _cut(text, CARD_LIMITS[field])
        new.update({k: v for k, v in (("step", step), ("total", total)) if v is not None})
        with self._change():
            row = self._here(pid)
            began = new.get("job", row["job"]) != row["job"]
            if began:
                new = {"step": None, "total": None, "done": None, "next": None, **new}
            step, total = new.get("step", row["step"]), new.get("total", row["total"])
            if any(n is not None and not 0 <= n <= 999 for n in (step, total)) or (
                step is not None and total is not None and step > total
            ):
                raise Refused("The step has to be between 0 and the number of steps.")
            if any(new.get(part, row[part]) != row[part] for part in ("step", "done")):
                new.setdefault("next", None)  # that is probably what has just been done
            self._set(row, **new, card_at=self.now())
            reached = began or (step, total) != (row["step"], row["total"])
            return began, bool(step) and step == total and reached

    # posts

    def post(self, pid: int | None, text: str, once: str | None = None) -> dict[str, Any]:
        """Add a post and work out who gets it. `pid` None is the owner, from the page. A post that
        is sent again because no answer came has the same `once`, and is not added twice."""
        if once and len(once) > 64:
            raise ValueError("no mark is that long")
        text = words.clean(text)
        if not text:
            raise Refused("The post is empty.")
        if len(text) > words.POST_MAX:
            raise Refused(f"That is {len(text)} characters. A post can have {words.POST_MAX}.")
        _no_secrets(text)
        with self._change():
            sender = None if pid is None else self._poster(pid)
            if sender:
                _no_labels(text)
            there = self._one(
                "SELECT id FROM posts WHERE once = ? AND win IS ?",
                *(once, sender["id"] if sender else None),
            )
            if there:
                return self._receipt(there["id"])
            targets = self._targets(sender, words.mentions(text))
            named = bool(targets) and (sender is not None or self._names_a_window(text))
            post = self._run(
                "INSERT INTO posts (at, win, name, emoji, text, once) VALUES (?, ?, ?, ?, ?, ?)",
                self.now(),
                *((sender["id"], sender["name"], sender["emoji"]) if sender else (None,) * 3),
                *(text, once),
            ).lastrowid
            for target in targets:
                state = "held" if sender and self._pair_is_paused(sender, target) else "waiting"
                wakes = "limited" if sender else "always" if named else "never"
                self._run(
                    "INSERT INTO deliveries (post, win, wakes, state) VALUES (?, ?, ?, ?)",
                    *(post, target["id"], wakes, state),
                )
            if sender is None:
                self._release_pairs({t["id"] for t in targets})
            return self._receipt(post)

    def _receipt(self, post: int | None) -> dict[str, Any]:
        sent = self._sent(post)
        held = [d["name"] for d in sent if d["state"] == "held"]
        return {"id": post, "to": [d["name"] for d in sent], "held": held}

    def has_posted(self, pid: int, seconds: float) -> bool:
        """Whether this window wrote something in the last so many seconds."""
        with self._lock:
            row, since = self._row(pid), self.now() - seconds
            found = "SELECT 1 FROM posts WHERE win = ? AND at > ?"
            return bool(row and self._one(found, row["id"], since))

    def react(self, pid: int | None, post_id: int, emoji: str) -> None:
        """Add a reaction, or take it back when it is already there."""
        emoji = _emoji(emoji)
        with self._change():
            who = 0 if pid is None else self._poster(pid)["id"]
            if not self._db.execute("SELECT 1 FROM posts WHERE id = ?", (post_id,)).fetchone():
                raise Refused(f"There is no post {post_id}.")
            gone = self._run(
                "DELETE FROM reactions WHERE post = ? AND win = ? AND emoji = ?",
                post_id,
                who,
                emoji,
            ).rowcount
            if not gone:
                self._run("INSERT INTO reactions VALUES (?, ?, ?)", post_id, who, emoji)

    def take(self, pid: int) -> list[str]:
        """Lines this window may get now. An idle one is only woken by a post that may wake it, and
        not by an old one: a window can come back after weeks. Without its hooks it gets nothing,
        because the safety catch is one of them: after each delivery one has to be heard from
        first. Claude Code reports every post it takes in."""
        with self._change():
            row = self._row(pid)
            if row is None or row["away"] or not row["hooks"] or row["sent_at"]:
                return []
            waiting = self._all(
                "SELECT d.post, d.wakes, p.* FROM deliveries d JOIN posts p ON p.id = d.post"
                f" WHERE d.win = ? AND d.state = 'waiting' AND {OPENLY} ORDER BY d.post",
                row["id"],
            )
            if not waiting:
                return []
            batch = self._one("SELECT coalesce(max(batch), 0) + 1 FROM deliveries")[0]
            if row["state"] != "working":
                reasons = {w["wakes"] for w in waiting if self.now() - w["at"] < WAKES_FOR}
                if "always" not in reasons:
                    if "limited" not in reasons or not self._may_wake(row):
                        return []
                    self._run("INSERT INTO wakes VALUES (?, ?)", batch, self.now())
                self._set(row, state="working", state_at=self.now(), heard_at=self.now(), hooks=0)
            taken: list[str] = []
            for w in waiting:
                lines = words.lines(self._label(w), w["text"])
                if taken and sum(words.units(line) + 1 for line in taken + lines) > PORTION:
                    break
                taken += lines
                self._run(
                    "UPDATE deliveries SET state = 'sent', batch = ? WHERE post = ? AND win = ?",
                    *(batch, w["post"], row["id"]),
                )
            self._set(row, sent_at=self.now())
            return taken

    def on_its_way(self, pid: int) -> int:
        """The number of the last take, for the receipt."""
        with self._lock:
            row = self._row(pid)
            sent = "SELECT coalesce(max(batch), 0) FROM deliveries WHERE state = 'sent' AND win = ?"
            return int(self._one(sent, row["id"])[0]) if row else 0

    def arrived(self, pid: int, batch: int | None = None) -> None:
        """This take reached the window, or without a number: all of them."""
        with self._change():
            self._settle(pid, "given", batch)

    def give_back(self, pid: int) -> None:
        """What was never confirmed didn't reach the window: offer it again. If it was to wake the
        window, that didn't happen either."""
        with self._change():
            row, batch = self._row(pid), self.on_its_way(pid)
            if row and batch:
                self._set(row, sent_at=0)
            if row and batch and not row["hooks"]:
                self._run("DELETE FROM wakes WHERE batch = ?", batch)
                self._set(row, state="idle", hooks=1)
            self._settle(pid, "waiting")

    def _settle(self, pid: int, state: str, batch: int | None = None) -> None:
        self._run(
            "UPDATE deliveries SET state = ? WHERE state = 'sent' AND coalesce(? = batch, 1)"
            " AND win IN (SELECT id FROM windows WHERE pid = ? AND closed_at IS NULL)",
            *(state, batch, pid),
        )

    # questions and other cards under "Needs you"

    def ask(
        self,
        pid: int,
        kind: str,
        text: str,
        at: float | None = None,
        agent: str = "",
        late: bool = False,
    ) -> None:
        """`late` is Claude Code's own notice, seconds after the prompt. It says less than the
        report of the prompt itself, so it counts only when there is no card."""
        if kind not in WINDOW_KINDS:
            raise ValueError("unknown kind")
        secret = find_secret(text)
        if secret and kind == "ask":
            _no_secrets(text)
        if secret:
            text = f"(Not shown: it looks like it contains {secret}.)"
        text = _cut(words.clean(text), words.POST_MAX)
        at = self._when(at)
        with self._change():
            row = self._here(pid) if kind == "ask" else self._row(pid)
            if row is None or row["away"]:
                return
            if row["private"]:
                text = ""
            prompts = f"SELECT 1 FROM asks WHERE win = ? AND cleared != ? AND kind IN {PROMPTS}"
            if late and self._one(prompts, row["id"], GONE):
                return
            overtaken = self._one(
                "SELECT 1 FROM clears WHERE win = ? AND kind = ? AND at >= ?"
                " AND (agent IN (?, ?) OR ?)",
                *(row["id"], kind, at - late, agent, ALL_AGENTS, late),
            )
            known = "SELECT 1 FROM asks WHERE win = ? AND kind = ? AND agent = ? AND at >= ?"
            if overtaken or (kind != "ask" and self._one(known, row["id"], kind, agent, at)):
                return  # its answer or a later question was faster, or it came twice
            self._clear("win = ? AND kind = ? AND agent = ?", row["id"], kind, agent)
            self._run(
                "INSERT INTO asks (win, kind, text, at, agent) VALUES (?, ?, ?, ?, ?)",
                *(row["id"], kind, text, at, agent),
            )

    def clear_asks(
        self,
        pid: int,
        kinds: Iterable[str] = FROM_HOOKS,
        at: float | None = None,
        agent: str = "",
    ) -> None:
        at = self._when(at)
        with self._change():
            row = self._row(pid)
            if row is None:
                return
            for kind in kinds:
                self._run(  # with the columns named; the SQLite of Red Hat 9 needs that
                    "INSERT INTO clears VALUES (?, ?, ?, ?)"
                    " ON CONFLICT (win, kind, agent) DO UPDATE SET at = max(at, excluded.at)",
                    *(row["id"], kind, agent, at),
                )
                self._clear(
                    "win = ? AND kind = ? AND at <= ? AND ? IN (agent, ?)",
                    *(row["id"], kind, at, agent, ALL_AGENTS),
                )

    def clear_ask(self, ask_id: int) -> None:
        """The person puts a card away. Its window still says that it waits, when it does."""
        with self._change():
            if not self._let_continue(ask_id):
                self._run(
                    f"UPDATE asks SET text = '', cleared = CASE WHEN kind IN {PROMPTS} THEN ?"
                    " ELSE ? END WHERE id = ? AND NOT cleared",
                    *(PUT_AWAY, GONE, ask_id),
                )

    def allow_pair(self, ask_id: int) -> None:
        with self._change():
            self._let_continue(ask_id)

    # what the page and `perch read` show

    def posts(
        self, query: str = "", before: int | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        like = "%" + re.sub(r"([%_\\])", r"\\\1", words.clean(query)) + "%"
        with self._lock:
            rows = self._all(
                "SELECT * FROM posts p WHERE (text LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\')"
                f" AND {OPENLY} AND id < ? ORDER BY id DESC LIMIT ?",
                *(like, like, before if before is not None else 2**62, max(1, min(limit, 200))),
            )
            return [self._post(row) for row in rows]

    def snapshot(
        self,
        helped: Callable[[int], bool] = lambda pid: True,
        alone: Callable[[int], bool] = lambda pid: False,
    ) -> dict[str, Any]:
        """`helped` says whether something brings posts to a window while nobody types there, and
        `alone` whether the owner lets it work alone."""
        with self._change():
            self._may_wake()
            rows = {row["id"]: row for row in self._open_rows() if not row["away"]}
            asks = []
            open_cards = f"SELECT * FROM asks WHERE NOT cleared AND {ASKED} ORDER BY at, id"
            for ask in self._all(open_cards):
                one, two = (_who(rows.get(ask[key])) for key in ("win", "other"))
                hidden = bool(ask["win"] in rows and rows[ask["win"]]["private"])
                asks.append(
                    {
                        "id": ask["id"],
                        "kind": ask["kind"],
                        "text": "" if hidden else ask["text"],
                        "at": ask["at"],
                        "window": one,
                        "other": two,
                    }
                )
            waits = (
                f"SELECT win FROM asks WHERE cleared != ? AND kind IN {WINDOW_KINDS} AND {ASKED}"
            )
            blocked = {ask["win"] for ask in self._all(waits, GONE)}
            return {
                "owner": self.owner,
                "alerts": self.alerts,
                "asks": asks,
                "windows": [
                    {
                        **self._card(row, row["id"] in blocked, helped(row["pid"])),
                        "alone": alone(row["pid"]),
                    }
                    for row in rows.values()
                ],
                "posts": self.posts(limit=100),
            }

    # the rest is internal; every caller already holds the lock

    @contextmanager
    def _change(self) -> Iterator[None]:
        with self._lock:
            if self._db.in_transaction:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:  # or everything after this would never be saved
                    self._db.execute("ROLLBACK")
                raise

    def _run(self, sql: str, *args: Any) -> sqlite3.Cursor:
        return self._db.execute(sql, args)

    def _all(self, sql: str, *args: Any) -> list[Row]:
        return self._db.execute(sql, args).fetchall()

    def _one(self, sql: str, *args: Any) -> Any:
        return self._db.execute(sql, args).fetchone()

    def _set(self, row: Row, **values: Any) -> None:
        names = ", ".join(f"{name} = ?" for name in values)
        self._run(f"UPDATE windows SET {names} WHERE id = ?", *values.values(), row["id"])

    def _update(self, pid: int, **values: Any) -> None:
        with self._change():
            row = self._row(pid)
            if row:
                self._set(row, **values)

    def _row(self, pid: int) -> Row | None:
        row: Row | None = self._one(
            "SELECT * FROM windows WHERE pid = ? AND closed_at IS NULL ORDER BY id DESC", pid
        )
        return row

    def _open_rows(self) -> list[Row]:
        return self._all("SELECT * FROM windows WHERE closed_at IS NULL ORDER BY id")

    def _here(self, pid: int) -> Row:
        row = self._row(pid)
        if row is None or row["away"]:
            raise Refused("This window isn't on the feed. `perch join` puts it there.")
        return row

    def _poster(self, pid: int) -> Row:
        row = self._here(pid)
        if row["private"]:
            raise Refused("This window is private, so it doesn't post.")
        return row

    def _public(self, row: Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "pid": row["pid"],
            "name": row["name"],
            "emoji": row["emoji"],
            "named": bool(row["named"]),
            "state": row["state"],
            "told": bool(row["told"]),
            "hooks": bool(row["hooks"]),
            "private": bool(row["private"]),
            "left": bool(row["away"]),
        }

    # names

    def _reserved(self) -> set[str]:
        return {*NOT_NAMES, words.slug(self.owner or "")}

    def _free_name(self, wanted: str, keep: int | None = None) -> str:
        taken = {row["name"] for row in self._open_rows() if row["id"] != keep} | self._reserved()
        name, n = wanted, 1
        while name in taken:
            n += 1
            tail = f"-{n}"
            name = wanted[: words.NAME_MAX - len(tail)].rstrip("-") + tail
        return name

    def _bird(self) -> str:
        taken = {name for row in self._open_rows() for name in (row["name"], row["was"])}
        return random.choice([bird for bird in BIRDS if bird not in taken] or BIRDS)

    def _call(self, row: Row, name: str, emoji: str | None = None) -> None:
        """The window goes by this name now, and so do its posts. Others may have read the name it
        had, so that one still finds it."""
        emoji, was = emoji or row["emoji"], row["was"] if name == row["name"] else row["name"]
        self._set(row, name=name, emoji=emoji, was=was)
        self._run("UPDATE posts SET name = ?, emoji = ? WHERE win = ?", name, emoji, row["id"])

    def _free_emoji(self, wanted: str | None = None) -> str:
        taken = {row["emoji"] for row in self._open_rows()}
        if wanted and wanted not in taken:
            return wanted
        return random.choice([e for e in EMOJI if e not in taken] or EMOJI)

    def _retitle(self, row: Row, title: str | None) -> None:
        """A name from /rename counts when it is new, so it doesn't undo `perch name`."""
        if title and title != row["title"]:
            name = words.slug(title)
            if name:
                self._call(row, self._free_name(name, row["id"]))
            self._set(row, title=title, named=1 if name else row["named"])

    # closing and coming back

    def _close(self, row: Row) -> None:
        for ask in self._all(
            "SELECT * FROM asks WHERE kind = 'runaway' AND NOT cleared AND ? IN (win, other)",
            row["id"],
        ):  # the other window gets what was held; the count stays, in case this one comes back
            self._free_held(ask["win"], ask["other"])
            self._clear("id = ?", ask["id"])
        self._clear("win = ?", row["id"])
        self._miss(row)
        self._set(row, closed_at=self.now(), state="idle", running=0)

    def _miss(self, row: Row, state: str = "missed") -> None:
        """Missed posts come back when the window does. Dropped ones don't."""
        self._run(
            "UPDATE deliveries SET state = ?"
            " WHERE win = ? AND state IN ('waiting', 'held', 'sent')",
            *(state, row["id"]),
        )

    def _reopen(self, pid: int, session: str) -> Row | None:
        """The last card of this talk, also of one that `/clear` or `/branch` ended there."""
        row = self._one(
            "SELECT w.* FROM windows w JOIN talks t ON t.win = w.id"
            " WHERE t.session = ? AND w.closed_at IS NOT NULL ORDER BY t.rowid DESC",
            session,
        )
        if row is None:
            return None
        name, emoji = self._free_name(row["name"]), self._free_emoji(row["emoji"])
        now = {"state_at": self.now(), "heard_at": self.now()}
        self._set(row, pid=pid, closed_at=None, told=0, hooks=0, sent_at=0, **now)
        self._call(row, name, emoji)
        self._run(
            "UPDATE deliveries SET state = 'waiting' WHERE win = ? AND state = 'missed'", row["id"]
        )
        return self._row(pid)

    # who gets a post

    def _targets(self, sender: Row | None, names: list[str]) -> list[Row]:
        rows = [row for row in self._open_rows() if not row["away"]]
        here = {**{row["was"]: row for row in rows}, **{row["name"]: row for row in rows}}
        owner = {"owner", words.slug(self.owner or "owner")}
        if sender is None and (not names or set(names) & set(EVERYONE)):
            return rows
        targets = {}
        for name in names:
            if name in EVERYONE:
                only = f"Only {self.owner or 'the owner'} posts to everyone."
                raise Refused(f"{only} Name the windows instead.")
            if name in owner:
                continue
            row = here.get(name)
            if row is None:
                others = [
                    f"@{r['name']}" for r in rows if sender is None or r["id"] != sender["id"]
                ]
                now = f"Here now: {', '.join(others)}." if others else "No other window is here."
                code = "If that isn't meant as a name, put it in `backticks`."
                raise Refused(f"No window here is called @{name}. {now} {code}")
            if sender is None or row["id"] != sender["id"]:
                targets[row["id"]] = row
        return list(targets.values())

    def _names_a_window(self, text: str) -> bool:
        names = words.mentions(text)
        return bool(names) and not set(names) & set(EVERYONE)

    def _label(self, post: Row) -> str:
        age = self.now() - post["at"]
        when = f", {words.ago(age)}" if age >= A_WHILE else ""
        if post["win"] is not None:
            return f"@{post['name']}, another Claude window{when}:"
        everyone = "" if post["wakes"] == "always" else ", to every window"
        return f"{self._owner}, on the Perch page{everyone}{when}:"

    # limits

    def _may_wake(self, row: Row | None = None) -> bool:
        """Whether a window's post may wake another one. Says so on the page when it may not."""
        hour_ago = self.now() - 3600
        used = self._one("SELECT count(*) FROM wakes WHERE at > ?", hour_ago)[0]
        if used < WAKES_PER_HOUR:
            self._clear("kind = 'wakes'")
            return True
        if row and not self._one("SELECT 1 FROM asks WHERE kind = 'wakes' AND at > ?", hour_ago):
            text = (
                f"Windows woke each other {WAKES_PER_HOUR} times in the last hour. "
                f"For now their posts wait for a window's next turn, starting with @{row['name']}."
            )
            self._run("INSERT INTO asks (kind, text, at) VALUES ('wakes', ?, ?)", text, self.now())
        return False

    def _pair_is_paused(self, sender: Row, target: Row) -> bool:
        a, b = sorted((sender["id"], target["id"]))
        paused = self._one(
            "SELECT 1 FROM asks WHERE kind = 'runaway' AND NOT cleared AND win = ? AND other = ?",
            a,
            b,
        )
        if paused:
            return True
        after = self._one("SELECT max(after_post) FROM pairs WHERE a = ? AND b = ?", a, b)[0] or 0
        owner = self._one(
            "SELECT max(p.id) FROM posts p JOIN deliveries d ON d.post = p.id"
            " WHERE p.win IS NULL AND d.win IN (?, ?)",
            *(a, b),
        )[0]
        count = self._one(
            "SELECT count(*) FROM posts p JOIN deliveries d ON d.post = p.id"
            " WHERE p.id > ? AND p.at > ?"
            " AND ((p.win = ? AND d.win = ?) OR (p.win = ? AND d.win = ?))",
            *(max(after, owner or 0), self.now() - PAIR_SECONDS, a, b, b, a),
        )[0]
        if count < PAIR_POSTS:
            return False
        text = (
            f"@{sender['name']} and @{target['name']} sent each other {PAIR_POSTS} posts in "
            f"{PAIR_SECONDS // 60} minutes. New ones between them are on hold."
        )
        self._run(
            "INSERT INTO asks (win, other, kind, text, at) VALUES (?, ?, 'runaway', ?, ?)",
            *(a, b, text, self.now()),
        )
        return True

    def _release_pairs(self, windows: set[int]) -> None:
        for ask in self._all("SELECT * FROM asks WHERE kind = 'runaway' AND NOT cleared"):
            if {ask["win"], ask["other"]} & windows:
                self._let_continue(ask["id"])

    def _let_continue(self, ask_id: int) -> bool:
        ask = self._one("SELECT * FROM asks WHERE id = ? AND kind = 'runaway'", ask_id)
        if ask is None:
            return False
        a, b = ask["win"], ask["other"]
        newest = self._one("SELECT coalesce(max(id), 0) FROM posts")[0]
        self._run("INSERT OR REPLACE INTO pairs VALUES (?, ?, ?)", a, b, newest)
        self._free_held(a, b)
        self._clear("id = ?", ask_id)
        return True

    def _free_held(self, a: int, b: int) -> None:
        self._run(
            "UPDATE deliveries SET state = 'waiting' WHERE state = 'held' AND win IN (?, ?)"
            " AND post IN (SELECT id FROM posts WHERE win IN (?, ?))",
            *(a, b, a, b),
        )

    def _clear(self, where: str, *args: Any) -> None:
        """A question can be a whole command, so nothing of it is kept."""
        self._run(
            f"UPDATE asks SET cleared = ?, text = '' WHERE cleared != ? AND {where}",
            *(GONE, GONE, *args),
        )

    # what the page shows

    def _card(self, row: Row, waiting: bool, helped: bool) -> dict[str, Any]:
        last = max(row["state_at"], row["heard_at"], row["sent_at"])
        patience = STALE_AFTER if row["hooks"] else A_MOMENT  # a turn can say nothing for long
        heard = (row["hooks"] and not row["sent_at"]) or self.now() - last < patience
        card = {
            "id": row["id"],
            "name": row["name"],
            "emoji": row["emoji"],
            "state": "waiting" if waiting else row["state"],
            "posts": "never" if not heard else "always" if helped else "typing",
        }
        if row["private"]:
            return {**card, "private": True}
        updated, began = row["card_at"], row["state_at"]
        stale = card["state"] == "working" and self.now() - max(updated, began) >= STALE_AFTER
        fields = ("folder", "job", "step", "total", "done", "next", "running")
        return {
            **card,
            "private": False,
            **{field: row[field] for field in fields},
            "card_at": row["card_at"] or None,
            "stale_minutes": int((self.now() - (updated or began)) // 60) if stale else None,
        }

    def _sent(self, post: int | None) -> list[Row]:
        return self._all(
            "SELECT w.name, d.state FROM deliveries d JOIN windows w ON w.id = d.win"
            " WHERE d.post = ? ORDER BY w.id",
            post,
        )

    def _post(self, row: Row) -> dict[str, Any]:
        sent = self._sent(row["id"])
        reactions = self._all(
            "SELECT emoji, count(*) AS count, max(win = 0) AS mine FROM reactions WHERE post = ?"
            " GROUP BY emoji ORDER BY min(rowid)",
            row["id"],
        )
        return {
            "id": row["id"],
            "at": row["at"],
            "owner": row["win"] is None,
            "name": self._owner if row["win"] is None else row["name"],
            "emoji": row["emoji"],
            "text": row["text"],
            "to": [d["name"] for d in sent],
            "waiting": [d["name"] for d in sent if d["state"] == "waiting"],
            "held": [d["name"] for d in sent if d["state"] == "held"],
            "missed": [d["name"] for d in sent if d["state"] in ("missed", "dropped")],
            "reactions": [
                {"emoji": r["emoji"], "count": r["count"], "mine": bool(r["mine"])}
                for r in reactions
            ],
        }


def _who(row: Row | None) -> dict[str, Any] | None:
    return {"id": row["id"], "name": row["name"], "emoji": row["emoji"]} if row else None


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _title(title: str | None) -> str | None:
    title = words.clean(title or "")
    return None if find_secret(title) else _cut(title, 200) or None


def _no_secrets(text: str) -> None:
    kind = find_secret(text)
    if kind:
        raise Refused(f"That looks like it contains {kind}. Nothing was posted or kept.")


def _no_labels(text: str) -> None:
    if _FORGED.search(_plain(text)):
        raise Refused("That copies a label Perch puts on other people's posts. Reword it.")


def _plain(text: str) -> str:
    """Folded so look-alike forms match: wide letters, accents, capitals."""
    parts = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    return "".join(ch for ch in parts if unicodedata.category(ch) != "Mn").casefold()


def _picture(ch: str) -> bool:
    kind = unicodedata.category(ch)  # older Pythons don't know the newest emoji
    return kind == "So" or (kind == "Cn" and "\U0001f300" <= ch <= "\U0001fafd")


def _emoji(text: str) -> str:
    """Exactly one emoji: a symbol, a flag, or several symbols joined into one picture."""
    emoji = words.clean(text)
    parts = [re.sub("[\ufe0f\U0001f3fb-\U0001f3ff]", "", part) for part in emoji.split("\u200d")]
    one = all(len(part) == 1 and _picture(part) for part in parts)
    if len(parts) > 1 and _LETTERS.search(emoji):  # letters in boxes show side by side
        one = False
    if not _FLAG.fullmatch(emoji) and not (one and len(parts) <= 4):
        raise Refused("That isn't a single emoji.")
    return emoji
