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
WAKES_PER_HOUR = 10
PAIR_POSTS, PAIR_SECONDS = 6, 10 * 60
CARD_LIMITS = {"job": 120, "done": 400, "next": 200}
WINDOW_KINDS = ("box", "plan", "permission", "ask")
EVERYONE = ("all", "everyone")

BIRDS = """wren finch heron lark swift raven owl crane dove egret falcon gull hawk ibis kestrel
linnet magpie nuthatch oriole osprey petrel plover puffin quail rook sparrow starling stork swallow
tern thrush toucan warbler avocet bittern bunting condor curlew dunnock siskin""".split()
EMOJI = """🐦 🦉 🦆 🦅 🦢 🦜 🐧 🐤 🦩 🦚 🐝 🦋 🐢 🐙 🦊 🐼 🐨 🦁 🐸 🐳 🦀 🐞 🦔 🦦 🦥 🐬 🦒 🐘 🦓 🐿
🦎 🐌 🌵 🍄 🌻 🍀 🌈 ⭐ 🍉 🥝 🍋 🫐 🎈 🧩 🎸 🪁 🚲 ⛵""".split()

_FORGED = re.compile(r"on the perch page\s*(?:,[^:]{0,30})?:|another claude window\s*:")

_TABLES = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE windows (
    id INTEGER PRIMARY KEY, pid INTEGER NOT NULL, session TEXT NOT NULL, folder TEXT NOT NULL,
    title TEXT, name TEXT NOT NULL, emoji TEXT NOT NULL,
    state TEXT NOT NULL, state_at REAL NOT NULL, told INTEGER NOT NULL DEFAULT 0,
    private INTEGER NOT NULL DEFAULT 0, away INTEGER NOT NULL DEFAULT 0, closed_at REAL,
    job TEXT, step INTEGER, total INTEGER, done TEXT, next TEXT, card_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX open_windows ON windows (pid) WHERE closed_at IS NULL;
CREATE TABLE posts (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, win INTEGER, name TEXT, emoji TEXT, text TEXT NOT NULL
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
    at REAL NOT NULL, cleared INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE clears (win INTEGER, kind TEXT, at REAL NOT NULL, PRIMARY KEY (win, kind));
CREATE TABLE wakes (batch INTEGER PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE pairs (a INTEGER, b INTEGER, after_post INTEGER NOT NULL, PRIMARY KEY (a, b));
PRAGMA user_version = 1;
"""

Row = sqlite3.Row


class Refused(Exception):
    """The feed said no. The text is safe to show and never contains what was refused."""


class Store:
    def __init__(self, path: Path | str, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._lock = threading.RLock()
        self._last_batch: dict[int, int] = {}
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = Row
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = NORMAL")
        if not self._one("PRAGMA user_version")[0]:
            self._db.executescript("BEGIN;" + _TABLES + "COMMIT;")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # the owner

    @property
    def owner(self) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = 'owner'").fetchone()
            return str(row[0]) if row else None

    @owner.setter
    def owner(self, name: str) -> None:
        name = _cut(words.clean(name), 40)
        if not name:
            raise Refused("The name is empty.")
        _no_secrets(name)
        with self._change():
            self._run("INSERT OR REPLACE INTO meta VALUES ('owner', ?)", name)
            for row in self._open_rows():
                if row["name"] == words.slug(name):
                    self._set(row, name=self._free_name(row["name"], row["id"]))

    @property
    def _owner(self) -> str:
        return self.owner or "The owner"

    # windows

    def start(
        self, pid: int, session: str, cwd: str, title: str | None = None, source: str = "startup"
    ) -> dict[str, Any]:
        """Join, or keep the card this window already has."""
        title = None if find_secret(title or "") else title
        folder = _cut(words.clean(re.split(r"[\\/]", cwd.rstrip("\\/"))[-1]), 60)
        with self._change():
            row = self._row(pid)
            other_talk = source == "resume" and row is not None and row["session"] != session
            if row is not None and (source == "startup" or other_talk):
                self._close(row)
                row = None
            if row is None and source == "resume":
                row = self._reopen(pid, session)
            if row is None:
                name = self._free_name(words.slug(title or "") or self._bird())
                win = self._run(
                    "INSERT INTO windows"
                    " (pid, session, folder, title, name, emoji, state, state_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, 'idle', ?)",
                    *(pid, session, folder, title, name, self._free_emoji(), self._now()),
                ).lastrowid
            else:
                win = row["id"]
                self._run(
                    "UPDATE windows SET session = ?, folder = ? WHERE id = ?", session, folder, win
                )
                self._retitle(row, title)
            return self._public(self._one("SELECT * FROM windows WHERE id = ?", win))

    def window(self, pid: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._row(pid)
            return self._public(row) if row else None

    def open_pids(self) -> list[int]:
        with self._lock:
            return [row["pid"] for row in self._open_rows()]

    def set_told(self, pid: int) -> None:
        self._update(pid, told=1)

    def set_state(self, pid: int, state: str, at: float | None = None) -> None:
        """Reports can arrive out of order, so an older one is ignored."""
        at = self._now() if at is None else at
        with self._change():
            row = self._row(pid)
            if row and at >= row["state_at"] and state != row["state"]:
                self._set(row, state=state, state_at=at)

    def retitle(self, pid: int, title: str | None) -> None:
        title = None if find_secret(title or "") else title
        with self._change():
            row = self._row(pid)
            if row:
                self._retitle(row, title)

    def rename(self, pid: int, name: str, emoji: str | None = None) -> dict[str, Any]:
        _no_secrets(name)
        wanted = words.slug(name)
        if not wanted or wanted in self._reserved():
            raise Refused("That name can't be used. Try a short word, like a bird.")
        if emoji is not None:
            emoji = _emoji(emoji)
        with self._change():
            row = self._here(pid)
            for other in self._open_rows():
                if other["id"] != row["id"]:
                    if other["name"] == wanted:
                        raise Refused(f"@{wanted} is taken.")
                    if emoji and other["emoji"] == emoji:
                        raise Refused(f"{emoji} is taken by @{other['name']}.")
            self._set(row, name=wanted, emoji=emoji or row["emoji"])
            return self._public(self._row(pid) or row)

    def end(self, pid: int) -> None:
        with self._change():
            row = self._row(pid)
            if row:
                self._close(row)

    def set_left(self, pid: int, left: bool) -> None:
        with self._change():
            row = self._row(pid)
            if row:
                if left:
                    self._quit_talks(row)
                self._set(row, away=int(left))

    def set_private(self, window_id: int, on: bool) -> None:
        with self._change():
            self._run("UPDATE windows SET private = ? WHERE id = ?", int(on), window_id)

    def set_card(
        self,
        pid: int,
        *,
        job: str | None = None,
        step: int | None = None,
        total: int | None = None,
        done: str | None = None,
        next: str | None = None,
    ) -> None:
        texts = {"job": job, "done": done, "next": next}
        new: dict[str, Any] = {}
        for field, text in texts.items():
            if text is not None:
                _no_secrets(words.clean(text))
                new[field] = _cut(words.clean(text), CARD_LIMITS[field])
        new.update({k: v for k, v in (("step", step), ("total", total)) if v is not None})
        with self._change():
            row = self._here(pid)
            if "job" in new and new["job"] != row["job"]:
                new = {"step": None, "total": None, "done": None, "next": None, **new}
            step, total = new.get("step", row["step"]), new.get("total", row["total"])
            if any(n is not None and not 0 <= n <= 999 for n in (step, total)) or (
                step is not None and total is not None and step > total
            ):
                raise Refused("The step has to be between 0 and the number of steps.")
            self._set(row, **new, card_at=self._now())

    # posts

    def post(self, pid: int | None, text: str) -> dict[str, Any]:
        """Add a post and work out who gets it. `pid` None is the owner, from the page."""
        text = words.clean(text)
        if not text:
            raise Refused("The post is empty.")
        if len(text) > words.POST_MAX:
            raise Refused(f"That is {len(text)} characters. A post can have {words.POST_MAX}.")
        _no_secrets(text)
        with self._change():
            sender = None if pid is None else self._poster(pid)
            if sender and _FORGED.search(re.sub(f"[{words.JOINERS}]", "", text).casefold()):
                raise Refused("That copies a label Perch puts on other people's posts. Reword it.")
            targets = self._targets(sender, words.mentions(text))
            named = bool(targets) and (sender is not None or self._names_a_window(text))
            post = self._run(
                "INSERT INTO posts (at, win, name, emoji, text) VALUES (?, ?, ?, ?, ?)",
                self._now(),
                *((sender["id"], sender["name"], sender["emoji"]) if sender else (None,) * 3),
                text,
            ).lastrowid
            held = []
            for target in targets:
                state = "waiting"
                if sender and self._pair_is_paused(sender, target):
                    state = "held"
                    held.append(target["name"])
                wakes = "limited" if sender else "always" if named else "never"
                self._run(
                    "INSERT INTO deliveries (post, win, wakes, state) VALUES (?, ?, ?, ?)",
                    *(post, target["id"], wakes, state),
                )
            if sender is None:
                self._release_pairs({t["id"] for t in targets})
            return {"id": post, "to": [t["name"] for t in targets], "held": held}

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
        """Lines this window may get now. An idle one is only woken by a post that may wake it."""
        with self._change():
            row = self._row(pid)
            if row is None or row["away"]:
                return []
            waiting = self._all(
                "SELECT d.post, d.wakes, p.* FROM deliveries d JOIN posts p ON p.id = d.post"
                " WHERE d.win = ? AND d.state = 'waiting' ORDER BY d.post",
                row["id"],
            )
            if not waiting:
                return []
            batch = self._one("SELECT coalesce(max(batch), 0) + 1 FROM deliveries")[0]
            if row["state"] != "working":
                reasons = {w["wakes"] for w in waiting}
                if "always" not in reasons:
                    if "limited" not in reasons or not self._may_wake(row):
                        return []
                    self._run("INSERT INTO wakes VALUES (?, ?)", batch, self._now())
                self._set(row, state="working", state_at=self._now())
            self._run(
                "UPDATE deliveries SET state = 'given', batch = ?"
                " WHERE win = ? AND state = 'waiting'",
                *(batch, row["id"]),
            )
            self._last_batch[pid] = batch
            return [line for w in waiting for line in words.lines(self._label(w), w["text"])]

    def give_back(self, pid: int) -> None:
        """The last take never reached the window: offer it again."""
        with self._change():
            batch = self._last_batch.pop(pid, None)
            self._run("UPDATE deliveries SET state = 'waiting' WHERE batch = ?", batch)
            self._run("DELETE FROM wakes WHERE batch = ?", batch)

    # questions and other cards under "Needs you"

    def ask(self, pid: int, kind: str, text: str, at: float | None = None) -> None:
        text = _cut(words.clean(text), words.POST_MAX)
        secret = find_secret(text)
        if secret and kind == "ask":
            _no_secrets(text)
        if secret:
            text = f"(Not shown: it looks like it contains {secret}.)"
        at = self._now() if at is None else at
        with self._change():
            row = self._here(pid) if kind == "ask" else self._row(pid)
            if row is None or row["away"]:
                return
            cleared = self._db.execute(
                "SELECT at FROM clears WHERE win = ? AND kind = ?", (row["id"], kind)
            ).fetchone()
            if cleared and cleared["at"] >= at:
                return  # the answer overtook the question
            self._clear("win = ? AND kind = ?", row["id"], kind)
            self._run(
                "INSERT INTO asks (win, kind, text, at) VALUES (?, ?, ?, ?)",
                row["id"],
                kind,
                text,
                at,
            )

    def clear_asks(self, pid: int, kinds: Iterable[str], at: float | None = None) -> None:
        at = self._now() if at is None else at
        with self._change():
            row = self._row(pid)
            if row is None:
                return
            for kind in kinds:
                self._run("INSERT OR REPLACE INTO clears VALUES (?, ?, ?)", row["id"], kind, at)
                self._clear("win = ? AND kind = ? AND at <= ?", row["id"], kind, at)

    def clear_ask(self, ask_id: int) -> None:
        with self._change():
            if not self._let_continue(ask_id):
                self._clear("id = ?", ask_id)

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
                "SELECT * FROM posts WHERE (text LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\')"
                " AND id < ? ORDER BY id DESC LIMIT ?",
                *(like, like, before if before is not None else 2**62, max(1, min(limit, 200))),
            )
            return [self._post(row) for row in rows]

    def snapshot(self) -> dict[str, Any]:
        with self._change():
            self._may_wake()
            rows = {row["id"]: row for row in self._open_rows() if not row["away"]}
            asks = []
            for ask in self._all("SELECT * FROM asks WHERE NOT cleared ORDER BY at, id"):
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
            blocked = {a["window"]["id"] for a in asks if a["window"] and a["kind"] in WINDOW_KINDS}
            return {
                "owner": self.owner,
                "asks": asks,
                "windows": [self._card(row, row["id"] in blocked) for row in rows.values()],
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
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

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
            "name": row["name"],
            "emoji": row["emoji"],
            "state": row["state"],
            "told": bool(row["told"]),
            "private": bool(row["private"]),
            "left": bool(row["away"]),
        }

    # names

    def _reserved(self) -> set[str]:
        return {"owner", "you", *EVERYONE, words.slug(self.owner or "")}

    def _free_name(self, wanted: str, keep: int | None = None) -> str:
        taken = {row["name"] for row in self._open_rows() if row["id"] != keep} | self._reserved()
        name, n = wanted, 1
        while name in taken:
            n += 1
            tail = f"-{n}"
            name = wanted[: words.NAME_MAX - len(tail)].rstrip("-") + tail
        return name

    def _bird(self) -> str:
        taken = {row["name"] for row in self._open_rows()}
        return random.choice([bird for bird in BIRDS if bird not in taken] or BIRDS)

    def _free_emoji(self, wanted: str | None = None) -> str:
        taken = {row["emoji"] for row in self._open_rows()}
        if wanted and wanted not in taken:
            return wanted
        return random.choice([e for e in EMOJI if e not in taken] or EMOJI)

    def _retitle(self, row: Row, title: str | None) -> None:
        """A name from /rename counts when it is new, so it doesn't undo `perch name`."""
        if title and title != row["title"]:
            name = words.slug(title)
            values = {"name": self._free_name(name, row["id"])} if name else {}
            self._set(row, title=title, **values)

    # closing and coming back

    def _close(self, row: Row) -> None:
        self._quit_talks(row)
        self._set(row, closed_at=self._now(), state="idle")

    def _quit_talks(self, row: Row) -> None:
        for ask in self._all(
            "SELECT id FROM asks WHERE kind = 'runaway' AND NOT cleared AND ? IN (win, other)",
            row["id"],
        ):
            self._let_continue(ask["id"])
        self._clear("win = ?", row["id"])
        self._run(
            "UPDATE deliveries SET state = 'missed' WHERE win = ? AND state IN ('waiting', 'held')",
            row["id"],
        )

    def _reopen(self, pid: int, session: str) -> Row | None:
        row = self._one(
            "SELECT * FROM windows WHERE session = ? AND closed_at IS NOT NULL ORDER BY id DESC",
            session,
        )
        if row is None:
            return None
        name, emoji = self._free_name(row["name"]), self._free_emoji(row["emoji"])
        self._set(
            row, pid=pid, closed_at=None, told=0, name=name, emoji=emoji, state_at=self._now()
        )
        self._run(
            "UPDATE deliveries SET state = 'waiting' WHERE win = ? AND state = 'missed'", row["id"]
        )
        return self._row(pid)

    # who gets a post

    def _targets(self, sender: Row | None, names: list[str]) -> list[Row]:
        here = {row["name"]: row for row in self._open_rows() if not row["away"]}
        owner = {"owner", words.slug(self.owner or "owner")}
        if sender is None and (not names or set(names) & set(EVERYONE)):
            return list(here.values())
        targets = []
        for name in names:
            if name in EVERYONE:
                raise Refused(f"Only {self._owner} posts to everyone. Name the windows instead.")
            if name in here and (sender is None or here[name]["id"] != sender["id"]):
                targets.append(here[name])
            elif name not in here and name not in owner:
                others = [f"@{n}" for n in here if sender is None or n != sender["name"]]
                now = f"Here now: {', '.join(others)}." if others else "No other window is here."
                raise Refused(f"No window here is called @{name}. {now}")
        return targets

    def _names_a_window(self, text: str) -> bool:
        names = words.mentions(text)
        return bool(names) and not set(names) & set(EVERYONE)

    def _label(self, post: Row) -> str:
        if post["win"] is not None:
            return f"@{post['name']}, another Claude window:"
        everyone = "" if post["wakes"] == "always" else ", to every window"
        return f"{self._owner}, on the Perch page{everyone}:"

    # limits

    def _may_wake(self, row: Row | None = None) -> bool:
        """Whether a window's post may wake another one. Says so on the page when it may not."""
        hour_ago = self._now() - 3600
        used = self._one("SELECT count(*) FROM wakes WHERE at > ?", hour_ago)[0]
        if used < WAKES_PER_HOUR:
            self._clear("kind = 'wakes'")
            return True
        if row and not self._one("SELECT 1 FROM asks WHERE kind = 'wakes' AND at > ?", hour_ago):
            text = (
                f"Windows woke each other {WAKES_PER_HOUR} times in the last hour. "
                f"For now their posts wait for a window's next turn, starting with @{row['name']}."
            )
            self._run("INSERT INTO asks (kind, text, at) VALUES ('wakes', ?, ?)", text, self._now())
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
            *(max(after, owner or 0), self._now() - PAIR_SECONDS, a, b, b, a),
        )[0]
        if count < PAIR_POSTS:
            return False
        text = (
            f"@{sender['name']} and @{target['name']} sent each other {PAIR_POSTS} posts in "
            f"{PAIR_SECONDS // 60} minutes. New ones between them are on hold."
        )
        self._run(
            "INSERT INTO asks (win, other, kind, text, at) VALUES (?, ?, 'runaway', ?, ?)",
            *(a, b, text, self._now()),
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
        self._run(
            "UPDATE deliveries SET state = 'waiting' WHERE state = 'held' AND win IN (?, ?)"
            " AND post IN (SELECT id FROM posts WHERE win IN (?, ?))",
            *(a, b, a, b),
        )
        self._clear("id = ?", ask_id)
        return True

    def _clear(self, where: str, *args: Any) -> None:
        self._run(f"UPDATE asks SET cleared = 1 WHERE NOT cleared AND {where}", *args)

    # what the page shows

    def _card(self, row: Row, waiting: bool) -> dict[str, Any]:
        state = "waiting" if waiting else row["state"]
        card = {"id": row["id"], "name": row["name"], "emoji": row["emoji"], "state": state}
        if row["private"]:
            return {**card, "private": True}
        quiet = self._now() - max(row["card_at"], row["state_at"])
        stale = row["state"] == "working" and quiet >= STALE_AFTER
        fields = ("folder", "job", "step", "total", "done", "next")
        return {
            **card,
            "private": False,
            **{field: row[field] for field in fields},
            "card_at": row["card_at"] or None,
            "stale_minutes": int(quiet // 60) if stale else None,
        }

    def _post(self, row: Row) -> dict[str, Any]:
        sent = self._all(
            "SELECT w.name, d.state FROM deliveries d JOIN windows w ON w.id = d.win"
            " WHERE d.post = ? ORDER BY w.id",
            row["id"],
        )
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
            **{
                state: [d["name"] for d in sent if d["state"] == state]
                for state in ("waiting", "held", "missed")
            },
            "reactions": [
                {"emoji": r["emoji"], "count": r["count"], "mine": bool(r["mine"])}
                for r in reactions
            ],
        }


def _who(row: Row | None) -> dict[str, Any] | None:
    return {"id": row["id"], "name": row["name"], "emoji": row["emoji"]} if row else None


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _no_secrets(text: str) -> None:
    kind = find_secret(text)
    if kind:
        raise Refused(f"That looks like it contains {kind}. Nothing was posted or kept.")


def _emoji(text: str) -> str:
    emoji = words.clean(text)
    kinds = {unicodedata.category(ch) for ch in emoji if ch not in words.JOINERS}
    if not 1 <= len(emoji) <= 8 or "So" not in kinds or not kinds <= {"So", "Sk", "Mn"}:
        raise Refused("That isn't a single emoji.")
    return emoji
